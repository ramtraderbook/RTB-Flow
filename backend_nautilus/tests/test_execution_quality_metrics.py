"""Tests for execution-quality metrics: ATIT median + direction-aware adverse
slippage (bps) + partial-exit rate.

Pure-python (only BacktestMetrics) so it runs under plain pytest AND .venv-nautilus.
"""

from __future__ import annotations

from backend_nautilus.backtest.metrics import BacktestMetrics


# ── ATIT median (universal, computed inside calculate via proxies) ───────────────

def test_calculate_adds_median_durations() -> None:
    trades = [
        {"pnl_net": 10.0, "duration_seconds": 60},
        {"pnl_net": 20.0, "duration_seconds": 120},
        {"pnl_net": 30.0, "duration_seconds": 180},
    ]
    m = BacktestMetrics.calculate_from_event_ledger(trades, 1_000.0, [])
    # avg = 120, median = 120 (odd count, middle element)
    assert m["avg_duration_seconds"] == 120
    assert m["median_duration_seconds"] == 120
    # all winners → winner medians equal, loser medians zero
    assert m["median_winner_duration_seconds"] == 120
    assert m["median_loser_duration_seconds"] == 0


def test_median_even_count_averages_middle_pair() -> None:
    trades = [
        {"pnl_net": 1.0, "duration_seconds": 10},
        {"pnl_net": 1.0, "duration_seconds": 20},
        {"pnl_net": 1.0, "duration_seconds": 30},
        {"pnl_net": 1.0, "duration_seconds": 100},
    ]
    m = BacktestMetrics.calculate_from_event_ledger(trades, 1_000.0, [])
    # median of [10,20,30,100] = (20+30)/2 = 25; avg = 40 → median << avg (skew tell)
    assert m["median_duration_seconds"] == 25
    assert m["avg_duration_seconds"] == 40


def test_empty_metrics_include_median_keys() -> None:
    m = BacktestMetrics.calculate_from_event_ledger([], 1_000.0, [])
    assert m["median_duration_seconds"] == 0
    assert m["median_winner_duration_seconds"] == 0
    assert m["median_loser_duration_seconds"] == 0


# ── Direction-aware adverse slippage (bps) ──────────────────────────────────────

def test_execution_quality_long_adverse_slippage() -> None:
    # LONG: paid 0.5 over intended on entry (adverse), sold 0.55 under intended on
    # exit (adverse). Both must read as POSITIVE bps.
    trades = [{
        "direction": "LONG",
        "entry_intended_price": 100.0,
        "entry_fill_delta": 0.5,      # entry_price - intended = +0.5
        "exit_intended_price": 110.0,
        "exit_fill_delta": -0.55,     # exit_price - intended = -0.55
        "is_partial": False,
    }]
    eq = BacktestMetrics.execution_quality(trades)
    assert eq["trades_with_slippage"] == 1
    assert round(eq["avg_entry_slippage_bps"], 4) == 50.0   # 0.5/100 * 1e4
    assert round(eq["avg_exit_slippage_bps"], 4) == 50.0    # 0.55/110 * 1e4
    assert round(eq["avg_roundtrip_slippage_bps"], 4) == 100.0


def test_execution_quality_short_sign_flips() -> None:
    # SHORT: sold 1.0 UNDER intended on entry (adverse for a short), bought 0.95
    # OVER intended on exit (adverse). Both POSITIVE bps.
    trades = [{
        "direction": "SHORT",
        "entry_intended_price": 200.0,
        "entry_fill_delta": -1.0,     # sold lower than intended → adverse
        "exit_intended_price": 190.0,
        "exit_fill_delta": 0.95,      # bought higher than intended → adverse
        "is_partial": False,
    }]
    eq = BacktestMetrics.execution_quality(trades)
    assert round(eq["avg_entry_slippage_bps"], 4) == 50.0   # 1.0/200 * 1e4
    assert round(eq["avg_exit_slippage_bps"], 4) == 50.0    # 0.95/190 * 1e4


def test_execution_quality_favorable_fill_is_negative_bps() -> None:
    # LONG paid UNDER intended on entry → favorable → negative bps.
    trades = [{
        "direction": "LONG",
        "entry_intended_price": 100.0,
        "entry_fill_delta": -0.5,
        "exit_intended_price": 110.0,
        "exit_fill_delta": 0.55,      # sold higher than intended → favorable
        "is_partial": False,
    }]
    eq = BacktestMetrics.execution_quality(trades)
    assert round(eq["avg_entry_slippage_bps"], 4) == -50.0
    assert round(eq["avg_exit_slippage_bps"], 4) == -50.0


def test_raw_usd_average_would_hide_short_adversity() -> None:
    # Regression rationale: the OLD sign-naive USD average cancels a long's +0.5
    # against a short's -0.5 entry delta to ~0, hiding that BOTH were adverse.
    # The direction-aware bps must report both as positive (adverse).
    trades = [
        {"direction": "LONG", "entry_intended_price": 100.0, "entry_fill_delta": 0.5,
         "exit_intended_price": 100.0, "exit_fill_delta": 0.0, "is_partial": False},
        {"direction": "SHORT", "entry_intended_price": 100.0, "entry_fill_delta": -0.5,
         "exit_intended_price": 100.0, "exit_fill_delta": 0.0, "is_partial": False},
    ]
    raw_avg = (0.5 + (-0.5)) / 2  # = 0.0 — the misleading legacy figure
    eq = BacktestMetrics.execution_quality(trades)
    assert raw_avg == 0.0
    assert round(eq["avg_entry_slippage_bps"], 4) == 50.0  # both adverse, not cancelled


def test_execution_quality_partial_exit_rate() -> None:
    trades = [
        {"direction": "LONG", "is_partial": True},
        {"direction": "LONG", "is_partial": False},
        {"direction": "SHORT", "is_partial": True},
        {"direction": "SHORT", "is_partial": False},
    ]
    eq = BacktestMetrics.execution_quality(trades)
    assert eq["trades_total"] == 4
    assert eq["partial_exit_count"] == 2
    assert eq["partial_exit_rate_pct"] == 50.0


def test_execution_quality_ignores_trades_without_slippage_fields() -> None:
    # Compat/Cribado-shaped dicts (no direction / intended prices) must not crash
    # and must not contribute slippage samples.
    trades = [
        {"pnl_net": 5.0, "duration_seconds": 30},          # no direction
        {"direction": "LONG", "entry_intended_price": 0.0,  # zero intended → skipped
         "entry_fill_delta": 1.0, "is_partial": False},
    ]
    eq = BacktestMetrics.execution_quality(trades)
    assert eq["trades_total"] == 2
    assert eq["trades_with_slippage"] == 0
    assert eq["avg_entry_slippage_bps"] == 0.0
    assert eq["worst_entry_slippage_bps"] == 0.0


def test_execution_quality_worst_case_tracks_max() -> None:
    trades = [
        {"direction": "LONG", "entry_intended_price": 100.0, "entry_fill_delta": 0.1,
         "exit_intended_price": 100.0, "exit_fill_delta": 0.0, "is_partial": False},
        {"direction": "LONG", "entry_intended_price": 100.0, "entry_fill_delta": 0.9,
         "exit_intended_price": 100.0, "exit_fill_delta": 0.0, "is_partial": False},
    ]
    eq = BacktestMetrics.execution_quality(trades)
    assert round(eq["worst_entry_slippage_bps"], 4) == 90.0  # 0.9/100 * 1e4
    assert round(eq["avg_entry_slippage_bps"], 4) == 50.0    # (10 + 90)/2
